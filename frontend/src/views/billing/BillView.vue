<script setup>
import { onMounted, reactive, ref } from 'vue'

import {
  billingApi,
  labelOf,
  ORDER_STATUSES,
  ORDER_STATUS_TAGS,
  userApi,
} from '@/api'
import { useCustomerScope } from '@/composables/useCustomerScope'
import PageCard from '@/components/PageCard.vue'
import { formatAmount, formatDateTime } from '@/utils/format'

/**
 * 账单查询：设计文档 3.2 的 GET /billing/statements。
 * 列表接口只给订单原始字段，账单需要客户名/任务号/计费时长/账期，
 * 这些由后端一次拼好，前端不再逐行反查用户表。
 */
const EMPTY_PAGE = { items: [], total: 0, page: 1, page_size: 20 }

const { isCustomer, selfName, canPickCustomer } = useCustomerScope()
const summary = ref(null)
const customers = ref([])
const orderOptions = ref([])
const result = ref({ ...EMPTY_PAGE })
const loading = ref(false)
const query = reactive({
  page: 1,
  page_size: 20,
  customer_id: null,
  status: null,
  start: null,
  end: null,
  keyword: '',
})

function cleanQuery() {
  return Object.fromEntries(
    Object.entries(query).filter(
      ([, value]) => value !== null && value !== undefined && value !== '',
    ),
  )
}

async function load() {
  loading.value = true
  try {
    const [page, totals] = await Promise.all([
      billingApi.statements(cleanQuery()),
      billingApi.summary(),
    ])
    result.value = page
    summary.value = totals
  } finally {
    loading.value = false
  }
}

/**
 * 订单号候选：一次拉 200 条（后端分页上限），不带任何筛选条件，
 * 否则选中一条之后就换不到别的单号了。
 */
async function loadOrderOptions() {
  const page = await billingApi.statements({ page: 1, page_size: 200 })
  orderOptions.value = page.items ?? []
}

function onSearch() {
  query.page = 1
  load()
}

onMounted(async () => {
  if (canPickCustomer.value) customers.value = await userApi.customerOptions()
  await Promise.all([load(), loadOrderOptions()])
})
</script>

<template>
  <div v-loading="loading" class="acc-page">
    <PageCard :title="isCustomer ? '我的账单汇总' : '账单汇总'" subtitle="按筛选区间统计应收 / 已收">
      <el-descriptions v-if="summary" :column="4" border>
        <el-descriptions-item label="订单数">{{ summary.order_count }}</el-descriptions-item>
        <el-descriptions-item label="订单总额">
          ¥ {{ formatAmount(summary.total_amount) }}
        </el-descriptions-item>
        <el-descriptions-item label="已付金额">
          ¥ {{ formatAmount(summary.paid_amount) }}
        </el-descriptions-item>
        <el-descriptions-item label="待付金额">
          ¥ {{ formatAmount(summary.unpaid_amount) }}
        </el-descriptions-item>
      </el-descriptions>
      <el-empty v-else description="暂无账单数据" />
    </PageCard>

    <PageCard title="账单查询" subtitle="客户对账明细">
      <template #extra>
        <el-select
          v-model="query.keyword"
          clearable
          filterable
          placeholder="订单号"
          style="width: 200px"
          @change="onSearch"
        >
          <el-option
            v-for="item in orderOptions"
            :key="item.order_no"
            :label="item.order_no"
            :value="item.order_no"
          />
        </el-select>
        <el-select
          v-if="canPickCustomer"
          v-model="query.customer_id"
          clearable
          filterable
          placeholder="客户"
          style="width: 180px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option v-for="item in customers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select
          v-model="query.status"
          clearable
          placeholder="状态"
          style="width: 120px; margin-left: 8px"
          @change="onSearch"
        >
          <el-option
            v-for="(label, value) in ORDER_STATUSES"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
        <el-date-picker
          v-model="query.start"
          type="date"
          value-format="YYYY-MM-DD"
          placeholder="账期起"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        />
        <el-date-picker
          v-model="query.end"
          type="date"
          value-format="YYYY-MM-DD"
          placeholder="账期止"
          style="width: 140px; margin-left: 8px"
          @change="onSearch"
        />
        <el-button style="margin-left: 8px" @click="onSearch">查询</el-button>
      </template>

      <el-alert
        v-if="isCustomer"
        type="info"
        :closable="false"
        show-icon
        :title="`当前账号：${selfName}，仅展示本账号账单`"
        class="bill__scope"
      />

      <el-table :data="result.items" border stripe max-height="520">
        <el-table-column prop="order_no" label="订单号" min-width="160" />
        <el-table-column prop="customer_name" label="客户" min-width="140" />
        <el-table-column label="关联任务" min-width="140">
          <template #default="{ row }">{{ row.job_no || '-' }}</template>
        </el-table-column>
        <el-table-column label="计费时长" min-width="110">
          <template #default="{ row }">{{ Number(row.usage_hours).toFixed(2) }} h</template>
        </el-table-column>
        <el-table-column label="单价" min-width="110">
          <template #default="{ row }">¥ {{ formatAmount(row.unit_price) }}</template>
        </el-table-column>
        <el-table-column label="金额" min-width="120">
          <template #default="{ row }">¥ {{ formatAmount(row.total_amount) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="ORDER_STATUS_TAGS[row.status] || 'info'" size="small">
              {{ labelOf(ORDER_STATUSES, row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="账期" min-width="120">
          <template #default="{ row }">{{ row.period || '-' }}</template>
        </el-table-column>
        <el-table-column label="下单时间" min-width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="query.page"
        :page-size="query.page_size"
        :total="result.total"
        layout="total, prev, pager, next"
        class="bill__pager"
        @current-change="load"
      />
      <el-empty v-if="!result.items.length" description="所选条件下无账单" />
    </PageCard>
  </div>
</template>

<style scoped>
.bill__scope {
  margin-bottom: var(--acc-gap-base);
}

.bill__pager {
  justify-content: flex-end;
  margin-top: var(--acc-gap-base);
}
</style>
