<script setup>
import { computed, onMounted, ref } from 'vue'

import {
  JOB_STATUSES,
  JOB_STATUS_TAGS,
  JOB_TYPES,
  jobApi,
  labelOf,
  userApi,
} from '@/api'
import { useCustomerScope } from '@/composables/useCustomerScope'
import PageCard from '@/components/PageCard.vue'
import { formatDateTime } from '@/utils/format'

/** 资源用量：客户维度任务与 GPU/CPU 消耗；客户角色由后端锁到本账号 */
const { isCustomer, selfId, selfName, canPickCustomer } = useCustomerScope()
const customers = ref([])
const customerId = ref(null)
const jobs = ref([])
const loading = ref(false)
const keyword = ref('')

/** 合计行：客户最关心"我总共占了多少卡时"，逐行相加不如直接给结论 */
const totals = computed(() =>
  jobs.value.reduce(
    (acc, job) => {
      acc.gpu += job.gpu_num
      acc.cpu += job.cpu_num
      return acc
    },
    { gpu: 0, cpu: 0 },
  ),
)

async function load() {
  loading.value = true
  try {
    const params = { page: 1, page_size: 50 }
    if (customerId.value) params.customer_id = customerId.value
    if (keyword.value.trim()) params.keyword = keyword.value.trim()
    const page = await jobApi.list(params)
    jobs.value = page.items
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  if (isCustomer.value) {
    customerId.value = selfId.value
  } else if (canPickCustomer.value) {
    customers.value = await userApi.customerOptions()
  }
  await load()
})
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard title="资源用量" subtitle="客户算力任务消耗明细">
      <template #extra>
        <el-input
          v-model="keyword"
          clearable
          placeholder="任务号 / 资源池 / 客户"
          style="width: 200px"
          @keyup.enter="load"
          @clear="load"
        />
        <el-select
          v-if="canPickCustomer"
          v-model="customerId"
          clearable
          filterable
          placeholder="全部客户"
          style="width: 200px; margin-left: 8px"
          @change="load"
        >
          <el-option v-for="item in customers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <span v-else class="usage__who">{{ selfName }}</span>
        <el-button type="primary" style="margin-left: 8px" @click="load">查询</el-button>
      </template>

      <el-descriptions :column="3" border class="usage__totals">
        <el-descriptions-item label="任务数">{{ jobs.length }}</el-descriptions-item>
        <el-descriptions-item label="GPU 合计">{{ totals.gpu }} 卡</el-descriptions-item>
        <el-descriptions-item label="CPU 合计">{{ totals.cpu }} 核</el-descriptions-item>
      </el-descriptions>

      <el-table :data="jobs" border stripe max-height="520">
        <el-table-column prop="job_no" label="任务编号" min-width="150" />
        <el-table-column label="类型" width="110">
          <template #default="{ row }">{{ labelOf(JOB_TYPES, row.job_type) }}</template>
        </el-table-column>
        <el-table-column prop="gpu_num" label="GPU" width="80" />
        <el-table-column prop="cpu_num" label="CPU" width="90" />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="JOB_STATUS_TAGS[row.status] || 'info'" size="small">
              {{ labelOf(JOB_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="开始时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.start_time) }}</template>
        </el-table-column>
        <el-table-column label="结束时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.end_time) }}</template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!jobs.length" description="暂无用量记录" />
    </PageCard>
  </div>
</template>

<style scoped>
.usage__totals {
  margin-bottom: var(--acc-gap-base);
}

.usage__who {
  color: var(--acc-text-secondary);
  font-size: 13px;
}
</style>
