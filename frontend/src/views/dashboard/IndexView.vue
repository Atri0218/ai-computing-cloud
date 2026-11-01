<script setup>
import { computed, onMounted, ref } from 'vue'

import { ALERT_LEVELS, dashboardApi, JOB_STATUSES, labelOf } from '@/api'
import BarChart from '@/components/charts/BarChart.vue'
import LineChart from '@/components/charts/LineChart.vue'
import PageCard from '@/components/PageCard.vue'
import { useCustomerScope } from '@/composables/useCustomerScope'

/** 运营看板：1920x1080 大屏布局。大屏模式由用户在顶栏主动开启，不在此处自动切换
 *  客户角色只看自己的任务口径：/dashboard/overview 对客户已经只下发本人数据，
 *  设备/资源池/告警/能耗这些平台侧卡片在这里一并隐藏，避免出现整排 0。 */
const { isCustomer } = useCustomerScope()
const overview = ref(null)
const loading = ref(false)

const poolSeries = computed(() => [
  {
    name: 'GPU 利用率(%)',
    data: (overview.value?.pool_utilization ?? []).map((item) => Number(item.gpu_usage_rate)),
  },
  {
    name: 'CPU 利用率(%)',
    data: (overview.value?.pool_utilization ?? []).map((item) => Number(item.cpu_usage_rate)),
  },
])
const poolX = computed(() => (overview.value?.pool_utilization ?? []).map((item) => item.pool_name))

/** 能效趋势：看板要求「能效趋势」，单点 latest_pue 画不出曲线，用服务端的 30 日序列 */
const pueTrend = computed(() => overview.value?.pue_trend ?? [])
const pueTrendX = computed(() => pueTrend.value.map((item) => item.date))
const pueTrendY = computed(() => pueTrend.value.map((item) => Number(item.pue)))

/** 任务吞吐：每日完成任务数，服务端已按天补零，轴上不会出现空洞 */
const throughput = computed(() => overview.value?.job_throughput ?? [])
const throughputX = computed(() => throughput.value.map((item) => item.date))
const throughputY = computed(() => throughput.value.map((item) => item.finished))
const throughputTotal = computed(() =>
  throughput.value.reduce((sum, item) => sum + item.finished, 0),
)
const jobStatusTotal = computed(() =>
  Object.values(overview.value?.job_status ?? {}).reduce((sum, count) => sum + count, 0),
)

async function load() {
  loading.value = true
  try {
    overview.value = await dashboardApi.overview()
  } finally {
    loading.value = false
  }
}

onMounted(() => void load())
</script>

<template>
  <div v-loading="loading" class="dashboard acc-page acc-screen">
    <div class="acc-screen-grid">
      <PageCard v-if="isCustomer" class="dashboard__stat">
        <p class="dashboard__label">我的运行中任务</p>
        <p class="dashboard__value">{{ overview?.job_status?.running ?? 0 }}</p>
      </PageCard>
      <PageCard v-if="isCustomer" class="dashboard__stat">
        <p class="dashboard__label">我的排队任务</p>
        <p class="dashboard__value">{{ overview?.job_status?.queued ?? 0 }}</p>
      </PageCard>
      <PageCard v-if="isCustomer" class="dashboard__stat">
        <p class="dashboard__label">我的已完成（近 30 日）</p>
        <p class="dashboard__value">{{ throughputTotal }}</p>
      </PageCard>
      <PageCard v-if="isCustomer" class="dashboard__stat">
        <p class="dashboard__label">我的任务总数</p>
        <p class="dashboard__value">{{ jobStatusTotal }}</p>
      </PageCard>

      <PageCard v-if="!isCustomer" class="dashboard__stat">
        <p class="dashboard__label">GPU 已用 / 总量</p>
        <p class="dashboard__value">
          {{ overview?.total_gpu_used ?? 0 }} / {{ overview?.total_gpu_capacity ?? 0 }}
        </p>
      </PageCard>
      <PageCard v-if="!isCustomer" class="dashboard__stat">
        <p class="dashboard__label">运行中任务</p>
        <p class="dashboard__value">{{ overview?.job_status?.running ?? 0 }}</p>
      </PageCard>
      <PageCard v-if="!isCustomer" class="dashboard__stat">
        <p class="dashboard__label">未闭环告警</p>
        <p class="dashboard__value dashboard__value--danger">
          {{ overview?.alert_open_count ?? 0 }}
        </p>
      </PageCard>
      <PageCard v-if="!isCustomer" class="dashboard__stat">
        <p class="dashboard__label">最新 PUE</p>
        <p class="dashboard__value">{{ overview?.latest_pue ?? '-' }}</p>
      </PageCard>
    </div>

    <PageCard v-if="!isCustomer" title="资源池利用率" subtitle="柱状图：GPU / CPU 利用率对比">
      <div class="acc-chart">
        <BarChart :x-data="poolX" :series="poolSeries" y-name="%" :y-max="100" />
      </div>
    </PageCard>

    <div class="acc-screen-grid--2">
      <PageCard v-if="!isCustomer" title="能效趋势" subtitle="折线图：近 30 日 PUE">
        <div class="acc-chart">
          <LineChart :x-data="pueTrendX" name="PUE" :data="pueTrendY" y-name="PUE" />
        </div>
        <el-empty v-if="!pueTrend.length" description="暂无能效数据" />
      </PageCard>

      <PageCard
        :title="isCustomer ? '我的任务吞吐' : '任务吞吐'"
        :subtitle="isCustomer ? '折线图：本人近 30 日完成任务数' : '折线图：近 30 日完成任务数'"
      >
        <div class="acc-chart">
          <LineChart :x-data="throughputX" name="完成任务" :data="throughputY" y-name="个" />
        </div>
        <p class="dashboard__hint">近 30 日累计完成 {{ throughputTotal }} 个任务</p>
      </PageCard>
    </div>

    <div class="acc-screen-grid--2">
      <PageCard :title="isCustomer ? '我的任务状态分布' : '任务状态分布'">
        <el-tag v-for="(count, status) in overview?.job_status ?? {}" :key="status" class="dashboard__tag">
          {{ labelOf(JOB_STATUSES, status) }}：{{ count }}
        </el-tag>
        <el-empty v-if="!Object.keys(overview?.job_status ?? {}).length" description="暂无任务" />
      </PageCard>

      <PageCard v-if="!isCustomer" title="告警级别分布">
        <el-tag
          v-for="(count, level) in overview?.alert_by_level ?? {}"
          :key="level"
          class="dashboard__tag"
          :type="level === 'critical' ? 'danger' : level === 'warning' ? 'warning' : 'info'"
        >
          {{ labelOf(ALERT_LEVELS, level) }}：{{ count }}
        </el-tag>
        <el-empty v-if="!Object.keys(overview?.alert_by_level ?? {}).length" description="暂无告警" />
      </PageCard>
    </div>
  </div>
</template>

<style scoped>
.dashboard__label {
  margin: 0;
  font-size: 13px;
  color: var(--acc-text-secondary);
}

.dashboard__value {
  margin: var(--acc-gap-sm) 0 0;
  font-size: var(--acc-screen-kpi);
  font-weight: 700;
  color: var(--acc-text-primary);
}

.dashboard__value--danger {
  color: var(--acc-color-danger);
}

.dashboard__tag {
  margin: 0 var(--acc-gap-sm) var(--acc-gap-sm) 0;
}

.dashboard__hint {
  margin: var(--acc-gap-sm) 0 0;
  font-size: 12px;
  color: var(--acc-text-secondary);
}
</style>
