<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { DEVICE_STATUSES, DEVICE_STATUS_TAGS, DEVICE_TYPES, deviceApi, labelOf, METRIC_TYPES } from '@/api'
import PageCard from '@/components/PageCard.vue'
import { formatDateTime, formatPercent } from '@/utils/format'

/**
 * 实时状态：走设计文档 3.2 的 GET /devices/{id}/status，
 * 一次请求同时拿到「当前状态 + 最新读数 + 最近序列 + 未闭环告警数」，
 * 比原来只拉指标列表再自己拼要少两次请求，也不会出现状态与指标不同步。
 * 轮询而非 WebSocket：数据源是采集器定时写入 t_device_metric，分钟级更新，
 * 长连接的复杂度换不来更高的新鲜度（生产要提速再换 SSE）。
 */
const POLL_INTERVAL_MS = 15_000

const devices = ref([])
// 设备 id 不连续（演示库是 7..19），写死 1 会一进来就撞 404 "设备[1]不存在"，
// 页面看着就是空的。所以先取真实设备列表，再选第一台。
const deviceId = ref(null)
const status = ref(null)
const loading = ref(false)

const metrics = computed(() => status.value?.recent ?? [])
const averageUsage = computed(() => {
  if (!metrics.value.length) return 0
  return metrics.value.reduce((sum, item) => sum + Number(item.usage_rate), 0) / metrics.value.length
})

// 下拉里显示的就是这行文本，所以搜索也按它匹配：类型要能搜"GPU 卡"这种中文标签，
// 直接匹配 d.device_type 的枚举值（gpu）会让用户的直觉输入落空。
function deviceLabel(d) {
  return `${d.device_code} · ${labelOf(DEVICE_TYPES, d.device_type)}`
}

const deviceKeyword = ref('')

function onDeviceSearch(keyword) {
  deviceKeyword.value = keyword
}

/**
 * 远程搜索式下拉：没输入时候选是空的（点开展示筛选提示），输入后才出模糊匹配结果。
 *
 * 这里敢把当前设备也筛掉，是因为回显文字由模板的 #label 插槽自己算；
 * 若依赖 el-select 的默认回显，它取的是已挂载过的 option，
 * 选中项一旦不在候选里，输入框就会退回显示设备 id。
 */
const pickerOptions = computed(() => {
  const keyword = deviceKeyword.value.trim().toLowerCase()
  if (!keyword) return []
  return devices.value.filter((d) => deviceLabel(d).toLowerCase().includes(keyword))
})

const pickerLabel = computed(() => {
  const picked = devices.value.find((d) => d.id === deviceId.value)
  return picked ? deviceLabel(picked) : ''
})

async function loadDevices() {
  const result = await deviceApi.list({ page: 1, page_size: 200 })
  devices.value = [...result.items].sort((a, b) => a.device_code.localeCompare(b.device_code))
  if (deviceId.value === null && devices.value.length) {
    deviceId.value = devices.value[0].id
  }
}

async function load() {
  if (!deviceId.value) return
  loading.value = true
  try {
    status.value = await deviceApi.status(deviceId.value)
  } finally {
    loading.value = false
  }
}

let timer = null
onMounted(async () => {
  await loadDevices()
  await load()
  timer = setInterval(load, POLL_INTERVAL_MS)
})

// 轮询定时器必须随组件卸载清掉，否则切页后仍在打接口
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="设备实时状态" subtitle="当前状态、最新读数与采集序列">
      <template #extra>
        <el-select
          v-model="deviceId"
          class="realtime__picker"
          placeholder="输入设备编码或类型筛选"
          filterable
          remote
          remote-show-suffix
          :remote-method="onDeviceSearch"
          @change="load"
        >
          <template #label>{{ pickerLabel }}</template>
          <!-- el-select 在 remote 且候选为空时会直接收起面板，除非给了 #empty 插槽；
               没插槽的话点输入框什么也不发生，用户只会以为下拉坏了。 -->
          <template #empty>
            <p class="realtime__picker-hint">
              {{ deviceKeyword.trim() ? '没有匹配的设备' : '输入设备编码或类型后筛选' }}
            </p>
          </template>
          <el-option
            v-for="d in pickerOptions"
            :key="d.id"
            :label="deviceLabel(d)"
            :value="d.id"
          />
        </el-select>
        <el-button type="primary" style="margin-left: 8px" @click="load">刷新</el-button>
      </template>

      <el-descriptions :column="4" border>
        <el-descriptions-item label="设备编码">
          {{ status?.device_code ?? '-' }}
        </el-descriptions-item>
        <el-descriptions-item label="运行状态">
          <el-tag :type="DEVICE_STATUS_TAGS[status?.status] ?? 'info'">
            {{ labelOf(DEVICE_STATUSES, status?.status) }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="最新采集">
          {{ formatDateTime(status?.collect_time) }}
        </el-descriptions-item>
        <el-descriptions-item label="未闭环告警">
          {{ status?.open_alert_count ?? 0 }}
        </el-descriptions-item>
      </el-descriptions>
    </PageCard>

    <PageCard title="最近采集指标" :subtitle="`类型取值：${Object.keys(METRIC_TYPES).join(' / ')}`">
      <el-table :data="metrics" border height="420">
        <el-table-column label="指标类型" min-width="140">
          <template #default="{ row }">{{ labelOf(METRIC_TYPES, row.metric_type) }}</template>
        </el-table-column>
        <el-table-column label="使用率" min-width="160">
          <template #default="{ row }">
            <el-progress :percentage="Number(row.usage_rate)" />
          </template>
        </el-table-column>
        <el-table-column prop="metric_value" label="指标值" min-width="120" />
        <el-table-column label="采集时间" min-width="180">
          <template #default="{ row }">{{ formatDateTime(row.collect_time) }}</template>
        </el-table-column>
      </el-table>

      <p class="realtime__summary">平均使用率：{{ formatPercent(averageUsage) }}</p>
      <el-empty v-if="!metrics.length" description="该设备暂无采集数据" />
    </PageCard>
  </div>
</template>

<style scoped>
.realtime__picker {
  width: 260px;
}

.realtime__picker-hint {
  margin: 0;
  padding: 12px 14px;
  font-size: 13px;
  color: var(--acc-text-secondary);
}

.realtime__summary {
  margin: var(--acc-gap-base) 0 0;
  font-size: 13px;
  color: var(--acc-text-secondary);
}
</style>
