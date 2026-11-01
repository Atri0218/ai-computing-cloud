<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { energyApi } from '@/api'
import LineChart from '@/components/charts/LineChart.vue'
import PageCard from '@/components/PageCard.vue'
import { useAppStore } from '@/stores/app'

/**
 * PUE 监控：大屏页（1920x1080），挂载即切大屏模式（隐藏侧边栏铺满）。
 * 上半屏走设计文档 3.2/3.3.2 的 GET /energy/pue?date=（单日快照 + 趋势描述），
 * 下半屏的曲线仍走 /energy/pue-trend：快照接口只回一句趋势文字，画不出折线。
 */
const appStore = useAppStore()
const snapshot = ref(null)
const points = ref([])
const loading = ref(false)
const days = ref(30)
// 快照默认取今天；无能效数据时后端返回业务错误，页面退化为「仅趋势」
const targetDate = ref(new Date().toISOString().slice(0, 10))

const xData = computed(() => points.value.map((item) => item.record_date))
const pueData = computed(() => points.value.map((item) => Number(item.pue)))
const energyData = computed(() => points.value.map((item) => Number(item.total_energy)))

const average = computed(() => {
  if (!pueData.value.length) return 0
  return pueData.value.reduce((sum, item) => sum + item, 0) / pueData.value.length
})

async function load() {
  loading.value = true
  try {
    // 快照缺失不应连带打断趋势图，所以两条请求各自兜底
    const [snap, trend] = await Promise.all([
      energyApi.pue(targetDate.value).catch(() => null),
      energyApi.pueTrend(days.value),
    ])
    snapshot.value = snap
    points.value = trend
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  appStore.setScreenMode(true)
  void load()
})

onUnmounted(() => appStore.setScreenMode(false))
</script>

<template>
  <div v-loading="loading" class="pue acc-page acc-screen">
    <div class="acc-screen-grid">
      <PageCard class="pue__kpi">
        <p class="pue__label">查询日期</p>
        <el-date-picker
          v-model="targetDate"
          type="date"
          value-format="YYYY-MM-DD"
          size="small"
          style="width: 100%"
          @change="load"
        />
      </PageCard>
      <PageCard class="pue__kpi">
        <p class="pue__label">{{ targetDate }} PUE</p>
        <p class="pue__value">{{ snapshot?.pue ?? '-' }}</p>
      </PageCard>
      <PageCard class="pue__kpi">
        <p class="pue__label">平均 PUE（近 {{ days }} 天）</p>
        <p class="pue__value">{{ average.toFixed(3) }}</p>
      </PageCard>
      <PageCard class="pue__kpi">
        <p class="pue__label">趋势回溯天数</p>
        <el-input-number v-model="days" :min="7" :max="365" size="small" @change="load" />
      </PageCard>
    </div>

    <PageCard v-if="snapshot" :title="`${snapshot.date} 能效快照`" :subtitle="snapshot.trend">
      <div class="acc-screen-grid">
        <div class="pue__cell">
          <p class="pue__label">IT 能耗</p>
          <p class="pue__cellValue">
            {{ snapshot.it_energy }} <span class="pue__unit">{{ snapshot.energy_unit }}</span>
          </p>
        </div>
        <div class="pue__cell">
          <p class="pue__label">制冷能耗</p>
          <p class="pue__cellValue">
            {{ snapshot.cooling_energy }} <span class="pue__unit">{{ snapshot.energy_unit }}</span>
          </p>
        </div>
        <div class="pue__cell">
          <p class="pue__label">总能耗</p>
          <p class="pue__cellValue">
            {{ snapshot.total_energy }} <span class="pue__unit">{{ snapshot.energy_unit }}</span>
          </p>
        </div>
        <div class="pue__cell">
          <p class="pue__label">碳排放</p>
          <p class="pue__cellValue">
            {{ snapshot.carbon_emission }} <span class="pue__unit">{{ snapshot.carbon_unit }}</span>
          </p>
        </div>
      </div>
    </PageCard>

    <PageCard title="PUE 趋势" subtitle="折线图：电源使用效率随时间变化" class="pue__chart-card">
      <div class="acc-chart">
        <LineChart :x-data="xData" name="PUE" :data="pueData" y-name="PUE" />
      </div>
    </PageCard>

    <PageCard title="总能耗趋势" subtitle="折线图：数据中心总能耗 kWh">
      <div class="acc-chart">
        <LineChart :x-data="xData" name="总能耗(kWh)" :data="energyData" y-name="kWh" />
      </div>
    </PageCard>
  </div>
</template>

<style scoped>
.pue__label {
  margin: 0;
  font-size: 13px;
  color: var(--acc-text-secondary);
}

.pue__value {
  margin: var(--acc-gap-sm) 0 0;
  font-size: var(--acc-screen-title);
  font-weight: 700;
  color: var(--acc-color-primary);
}

.pue__cellValue {
  margin: var(--acc-gap-sm) 0 0;
  font-size: var(--acc-screen-kpi);
  font-weight: 700;
  color: var(--acc-text-primary);
}

.pue__unit {
  font-size: 13px;
  font-weight: 400;
  color: var(--acc-text-secondary);
}

.pue__chart-card {
  min-height: 0;
}
</style>
