<script setup>
import { onMounted, ref } from 'vue'

import { energyApi } from '@/api'
import PageCard from '@/components/PageCard.vue'

/** 碳排核算：年度累计碳排 / 平均 PUE */
const year = ref(new Date().getFullYear())
const summary = ref(null)
const loading = ref(false)

async function load() {
  loading.value = true
  try {
    summary.value = await energyApi.carbon(year.value)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading" class="acc-page acc-screen">
    <PageCard title="碳排核算" subtitle="按年度统计碳排放与能效">
      <template #extra>
        <el-input-number v-model="year" :min="2000" :max="2100" />
        <el-button type="primary" style="margin-left: 8px" @click="load">核算</el-button>
      </template>

      <div v-if="summary" class="acc-screen-grid">
        <div class="carbon__kpi">
          <p class="carbon__label">核算年度</p>
          <p class="carbon__value">{{ summary.year }}</p>
        </div>
        <div class="carbon__kpi">
          <p class="carbon__label">累计碳排</p>
          <p class="carbon__value">
            {{ Number(summary.total_carbon).toFixed(2) }}
            <span class="carbon__unit">kgCO2e</span>
          </p>
        </div>
        <div class="carbon__kpi">
          <p class="carbon__label">平均 PUE</p>
          <p class="carbon__value carbon__value--primary">
            {{ Number(summary.avg_pue).toFixed(4) }}
          </p>
        </div>
        <div class="carbon__kpi">
          <p class="carbon__label">累计能耗</p>
          <p class="carbon__value">
            {{ Number(summary.total_energy).toFixed(2) }} <span class="carbon__unit">kWh</span>
          </p>
        </div>
      </div>
      <el-empty v-else description="暂无核算数据" />
    </PageCard>
  </div>
</template>

<style scoped>
.carbon__label {
  margin: 0;
  font-size: 13px;
  color: var(--acc-text-secondary);
}

.carbon__value {
  margin: var(--acc-gap-sm) 0 0;
  font-size: var(--acc-screen-kpi);
  font-weight: 700;
  color: var(--acc-text-primary);
}

.carbon__value--primary {
  color: var(--acc-color-primary);
}

.carbon__unit {
  font-size: 13px;
  font-weight: 400;
  color: var(--acc-text-secondary);
}
</style>
