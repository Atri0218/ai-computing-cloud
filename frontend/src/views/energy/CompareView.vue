<script setup>
import { computed, onMounted, ref } from 'vue'

import { energyApi } from '@/api'
import BarChart from '@/components/charts/BarChart.vue'
import PageCard from '@/components/PageCard.vue'
import { formatAmount } from '@/utils/format'

/** 能耗对比：IT 能耗 vs 制冷能耗 */
const start = ref('2026-01-01')
const end = ref(new Date().toISOString().slice(0, 10))
const metrics = ref([])
const loading = ref(false)

const totalIt = computed(() =>
  metrics.value.reduce((sum, item) => sum + Number(item.it_energy), 0),
)
const totalCooling = computed(() =>
  metrics.value.reduce((sum, item) => sum + Number(item.cooling_energy), 0),
)
const totalAll = computed(() =>
  metrics.value.reduce((sum, item) => sum + Number(item.total_energy), 0),
)
const coolingShare = computed(() =>
  totalAll.value ? ((totalCooling.value / totalAll.value) * 100).toFixed(1) : '0.0',
)

/** 图表只画最近 30 天：一整年的日粒度柱状图在 1080p 上会挤成一列毛刺 */
const recent = computed(() => metrics.value.slice(-30))
const xData = computed(() => recent.value.map((item) => item.record_date))
const series = computed(() => [
  { name: 'IT 能耗(kWh)', data: recent.value.map((item) => Number(item.it_energy)) },
  { name: '制冷能耗(kWh)', data: recent.value.map((item) => Number(item.cooling_energy)) },
])

async function load() {
  loading.value = true
  try {
    metrics.value = await energyApi.metrics(start.value, end.value)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page acc-screen">
    <PageCard title="能耗对比" subtitle="IT 能耗与制冷能耗对比">
      <template #extra>
        <el-date-picker v-model="start" type="date" value-format="YYYY-MM-DD" style="width: 160px" />
        <el-date-picker
          v-model="end"
          type="date"
          value-format="YYYY-MM-DD"
          style="width: 160px; margin-left: 8px"
        />
        <el-button type="primary" style="margin-left: 8px" @click="load">查询</el-button>
      </template>

      <div class="acc-screen-grid">
        <div class="compare__kpi">
          <p class="compare__label">IT 能耗合计</p>
          <p class="compare__value">{{ formatAmount(totalIt) }}<span class="compare__unit">kWh</span></p>
        </div>
        <div class="compare__kpi">
          <p class="compare__label">制冷能耗合计</p>
          <p class="compare__value">
            {{ formatAmount(totalCooling) }}<span class="compare__unit">kWh</span>
          </p>
        </div>
        <div class="compare__kpi">
          <p class="compare__label">总能耗合计</p>
          <p class="compare__value">{{ formatAmount(totalAll) }}<span class="compare__unit">kWh</span></p>
        </div>
        <div class="compare__kpi">
          <p class="compare__label">制冷占比</p>
          <p class="compare__value">{{ coolingShare }}<span class="compare__unit">%</span></p>
        </div>
      </div>
    </PageCard>

    <PageCard title="近 30 天构成" subtitle="柱状图：IT 能耗 / 制冷能耗">
      <div class="acc-chart">
        <BarChart :x-data="xData" :series="series" y-name="kWh" />
      </div>
      <el-empty v-if="!metrics.length" description="所选区间无能效数据" />
    </PageCard>

    <PageCard title="日明细">
      <el-table :data="metrics" border stripe max-height="520">
        <el-table-column prop="record_date" label="日期" min-width="140" />
        <el-table-column label="IT 能耗" min-width="130">
          <template #default="{ row }">{{ formatAmount(row.it_energy) }}</template>
        </el-table-column>
        <el-table-column label="制冷能耗" min-width="130">
          <template #default="{ row }">{{ formatAmount(row.cooling_energy) }}</template>
        </el-table-column>
        <el-table-column label="总能耗" min-width="130">
          <template #default="{ row }">{{ formatAmount(row.total_energy) }}</template>
        </el-table-column>
        <el-table-column prop="pue" label="PUE" min-width="100" />
        <el-table-column label="碳排" min-width="130">
          <template #default="{ row }">{{ formatAmount(row.carbon_emission) }} kgCO2</template>
        </el-table-column>
      </el-table>
    </PageCard>
  </div>
</template>

<style scoped>
.compare__label {
  margin: 0;
  font-size: 13px;
  color: var(--acc-text-secondary);
}

.compare__value {
  margin: var(--acc-gap-sm) 0 0;
  font-size: var(--acc-screen-kpi);
  font-weight: 700;
  color: var(--acc-text-primary);
}

.compare__unit {
  margin-left: var(--acc-gap-xs);
  font-size: 13px;
  font-weight: 400;
  color: var(--acc-text-secondary);
}
</style>
